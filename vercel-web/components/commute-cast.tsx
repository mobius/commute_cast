"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { Chapter, TranscriptCue } from "@/lib/types";

type Episode = {
  id: number; rank: number; score: number; reason: string; highlights: string[];
  podcast_title: string; title: string; description: string; audio_url: string;
  image_url: string; duration_seconds?: number; recommendation_date: string;
};
type Turn = { question: string; answer: string };
type VoicePhase = "idle" | "active" | "listening" | "thinking" | "answering";
const voicePhaseLabels: Record<VoicePhase, string> = {
  idle: "讨论",
  active: "已激活",
  listening: "倾听中",
  thinking: "生成中",
  answering: "回答中",
};

function authHeaders(token: string, json = false) {
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (json) headers["Content-Type"] = "application/json";
  return headers;
}
function minutes(seconds?: number) {
  return seconds ? `${Math.ceil(seconds / 60)} 分钟` : "未知时长";
}
function pcmBase64(samples: Int16Array) {
  const bytes = new Uint8Array(samples.buffer);
  let binary = "";
  for (let index = 0; index < bytes.length; index += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(index, index + 0x8000));
  }
  return btoa(binary);
}
function resample(input: Float32Array, inputRate: number) {
  const ratio = inputRate / 24000;
  const output = new Int16Array(Math.floor(input.length / ratio));
  for (let index = 0; index < output.length; index += 1) {
    const value = Math.max(-1, Math.min(1, input[Math.floor(index * ratio)]));
    output[index] = value < 0 ? value * 0x8000 : value * 0x7fff;
  }
  return output;
}

export function CommuteCast() {
  const audio = useRef<HTMLAudioElement>(null);
  const discussionView = useRef<HTMLDivElement>(null);
  const micStream = useRef<MediaStream | null>(null);
  const micContext = useRef<AudioContext | null>(null);
  const micProcessor = useRef<ScriptProcessorNode | null>(null);
  const micSource = useRef<MediaStreamAudioSourceNode | null>(null);
  const vadFrame = useRef<number | null>(null);
  const voiceActiveRef = useRef(false);
  const voiceBusyRef = useRef(false);
  const speakingRef = useRef(false);
  const lastVoiceRef = useRef(0);
  const speechStartedRef = useRef(0);
  const voiceChunks = useRef<Int16Array[]>([]);
  const preVoiceChunks = useRef<Int16Array[]>([]);
  const voiceCandidateRef = useRef(0);
  const resumeRef = useRef(false);
  const resumeTimer = useRef<number | null>(null);

  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [token, setToken] = useState("");
  const [episodes, setEpisodes] = useState<Episode[]>([]);
  const [selected, setSelected] = useState<Episode | null>(null);
  const [transcript, setTranscript] = useState<TranscriptCue[]>([]);
  const [chapters, setChapters] = useState<Chapter[]>([]);
  const [time, setTime] = useState(0);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [contentMode, setContentMode] = useState<"subtitles" | "discussion">("subtitles");
  const [voicePhase, setVoicePhase] = useState<VoicePhase>("idle");
  const [voiceActive, setVoiceActive] = useState(false);
  const [podcastSpeed, setPodcastSpeed] = useState(1);
  const [discussionSpeed, setDiscussionSpeed] = useState(1);
  const [voice, setVoice] = useState("wenrounansheng");
  const [error, setError] = useState("");

  async function load(accessToken = token) {
    setError("");
    const response = await fetch("/api/recommendations", { headers: authHeaders(accessToken) });
    if (!response.ok) throw new Error(response.status === 401 ? "需要访问令牌" : "无法读取推荐");
    const data = await response.json();
    setEpisodes(data.episodes);
  }

  useEffect(() => {
    const savedToken = localStorage.getItem("commute-cast-access-token") ?? "";
    const savedTheme = (localStorage.getItem("commute-cast-theme") ?? "") as "light" | "dark";
    const initialTheme = savedTheme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    setTheme(initialTheme);
    document.documentElement.dataset.theme = initialTheme;
    setToken(savedToken);
    load(savedToken).catch((cause) => setError(cause.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (contentMode === "discussion") {
      requestAnimationFrame(() => discussionView.current?.scrollTo({
        top: discussionView.current.scrollHeight, behavior: "smooth",
      }));
    }
  }, [contentMode, turns]);
  useEffect(() => () => stopVoice(), []);
  useEffect(() => {
    const syncFullscreen = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", syncFullscreen);
    return () => document.removeEventListener("fullscreenchange", syncFullscreen);
  }, []);

  function toggleTheme() {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.dataset.theme = next;
    localStorage.setItem("commute-cast-theme", next);
  }
  async function toggleFullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else if (document.documentElement.requestFullscreen) await document.documentElement.requestFullscreen();
      else setError("当前浏览器不支持网页全屏");
    } catch {
      setError("无法进入全屏，请检查浏览器权限");
    }
  }
  async function openEpisode(episode: Episode) {
    const response = await fetch(`/api/episodes/${episode.id}/content`, { headers: authHeaders(token) });
    if (!response.ok) throw new Error("无法读取字幕与章节");
    const data = await response.json();
    setSelected(episode); setTurns([]); setContentMode("subtitles");
    setTranscript(data.transcript); setChapters(data.chapters);
    location.hash = `episode-${episode.id}`;
    requestAnimationFrame(() => audio.current?.play().catch(() => {}));
  }
  function closeEpisode() {
    stopVoice(); audio.current?.pause(); setSelected(null);
    history.replaceState(null, "", location.pathname);
  }

  const activeCue = useMemo(() => {
    let index = -1;
    transcript.forEach((cue, cueIndex) => { if (cue.start <= time) index = cueIndex; });
    return index;
  }, [time, transcript]);
  const visibleCues = useMemo(() => {
    const start = activeCue < 0 ? 0 : Math.max(0, Math.min(transcript.length - 6, activeCue - 2));
    return transcript.slice(start, start + 6).map((cue, offset) => ({ ...cue, originalIndex: start + offset }));
  }, [activeCue, transcript]);
  const activeChapter = useMemo(() => {
    let index = 0;
    chapters.forEach((chapter, chapterIndex) => { if (chapter.start_seconds <= time) index = chapterIndex; });
    return index;
  }, [chapters, time]);

  function scheduleResume() {
    if (resumeTimer.current) clearTimeout(resumeTimer.current);
    resumeTimer.current = window.setTimeout(() => {
      if (!voiceBusyRef.current && !speakingRef.current && resumeRef.current) {
        setContentMode("subtitles"); audio.current?.play().catch(() => {}); resumeRef.current = false;
      }
    }, 10000);
  }
  function schedulePcm(base64: string, context: AudioContext, nextStart: { value: number }) {
    const bytes = Uint8Array.from(atob(base64), (character) => character.charCodeAt(0));
    const values = new Int16Array(bytes.buffer);
    const buffer = context.createBuffer(1, values.length, 24000);
    const channel = buffer.getChannelData(0);
    values.forEach((value, index) => { channel[index] = value / 32768; });
    const source = context.createBufferSource();
    source.buffer = buffer; source.playbackRate.value = discussionSpeed; source.connect(context.destination);
    const startAt = Math.max(context.currentTime + 0.04, nextStart.value);
    source.start(startAt);
    nextStart.value = startAt + buffer.duration / discussionSpeed;
  }
  async function submitVoice(samples: Int16Array) {
    if (!selected || voiceBusyRef.current) return;
    voiceBusyRef.current = true; setVoicePhase("thinking"); setContentMode("discussion");
    try {
      const response = await fetch("/api/voice", {
        method: "POST", headers: authHeaders(token, true),
        body: JSON.stringify({ episodeId: selected.id, positionSeconds: time, audio: pcmBase64(samples), voice }),
      });
      if (!response.ok || !response.body) {
        const result = await response.json();
        throw new Error(result.error || "语音讨论失败");
      }
      setTurns((current) => [...current, { question: "正在识别…", answer: "" }]);
      const updateLatestTurn = (patch: Partial<Turn>) => {
        setTurns((current) => current.map((turn, index) => (
          index === current.length - 1 ? { ...turn, ...patch } : turn
        )));
      };
      const context = new AudioContext({ sampleRate: 24000 });
      await context.resume();
      const nextStart = { value: context.currentTime + 0.08 };
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let pending = "";
      let answer = "";
      let streamError = "";
      while (true) {
        const { done, value } = await reader.read();
        pending += decoder.decode(value, { stream: !done });
        const lines = pending.split("\n");
        pending = done ? "" : lines.pop() || "";
        for (const line of lines) {
          if (!line.trim()) continue;
          const event = JSON.parse(line) as {
            type: string; audio?: string; delta?: string; question?: string; answer?: string; error?: string;
          };
          if (event.type === "question" && event.question) updateLatestTurn({ question: event.question });
          else if (event.type === "answer_delta" && event.delta) {
            answer += event.delta; updateLatestTurn({ answer });
          } else if (event.type === "audio" && event.audio) {
            setVoicePhase("answering"); schedulePcm(event.audio, context, nextStart);
          } else if (event.type === "done") {
            updateLatestTurn({
              question: event.question || "语音输入",
              answer: event.answer || answer || "语音回答",
            });
          } else if (event.type === "error") streamError = event.error || "语音讨论失败";
        }
        if (done) break;
      }
      if (streamError) throw new Error(streamError);
      const remaining = Math.max(0, nextStart.value - context.currentTime);
      if (remaining) await new Promise((resolve) => setTimeout(resolve, remaining * 1000));
      await context.close();
      setVoicePhase("active"); scheduleResume();
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "语音讨论失败";
      const answer = /\b402\b/.test(message)
        ? "StepFun API 返回 402：请检查账户余额、Realtime 模型权限与 API Key 的计费状态。"
        : message;
      setTurns((current) => [...current, { question: "语音输入", answer }]);
      setError(answer);
      setVoicePhase("active"); scheduleResume();
    } finally { voiceBusyRef.current = false; }
  }
  async function startVoice() {
    if (!selected) return;
    if (!navigator.mediaDevices) { setError("浏览器不支持麦克风"); return; }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      const context = new AudioContext();
      await context.resume();
      const source = context.createMediaStreamSource(stream);
      const analyser = context.createAnalyser();
      analyser.fftSize = 1024; analyser.smoothingTimeConstant = .35;
      const processor = context.createScriptProcessor(4096, 1, 1);
      processor.onaudioprocess = (event) => {
        if (voiceActiveRef.current && !voiceBusyRef.current) {
          const chunk = resample(event.inputBuffer.getChannelData(0), context.sampleRate);
          if (speakingRef.current) voiceChunks.current.push(chunk);
          else {
            preVoiceChunks.current.push(chunk);
            if (preVoiceChunks.current.length > 4) preVoiceChunks.current.shift();
          }
        }
      };
      source.connect(analyser); source.connect(processor); processor.connect(context.destination);
      micStream.current = stream; micContext.current = context; micProcessor.current = processor; micSource.current = source;
      voiceActiveRef.current = true; setVoiceActive(true); setVoicePhase("active"); setError("");
      const samples = new Uint8Array(analyser.fftSize);
      let noiseFloor = 0.0025;
      const finishSpeech = () => {
        speakingRef.current = false;
        const length = voiceChunks.current.reduce((sum, chunk) => sum + chunk.length, 0);
        const joined = new Int16Array(length);
        let offset = 0;
        voiceChunks.current.forEach((chunk) => { joined.set(chunk, offset); offset += chunk.length; });
        voiceChunks.current = [];
        if (joined.length > 14400) void submitVoice(joined);
        else setVoicePhase("active");
      };
      const monitor = () => {
        if (!voiceActiveRef.current) return;
        analyser.getByteTimeDomainData(samples);
        let energy = 0;
        for (const sample of samples) { const value = (sample - 128) / 128; energy += value * value; }
        const volume = Math.sqrt(energy / samples.length);
        const now = performance.now();
        if (!speakingRef.current && !voiceBusyRef.current && !voiceCandidateRef.current) {
          noiseFloor = noiseFloor * 0.985 + Math.min(volume, 0.012) * 0.015;
        }
        const speechThreshold = Math.max(0.007, noiseFloor * 2.8);
        const silenceThreshold = Math.max(0.0035, noiseFloor * 1.35);
        if (speakingRef.current && now - speechStartedRef.current > 12000) {
          finishSpeech();
        } else if (!voiceBusyRef.current && volume > speechThreshold) {
          if (!speakingRef.current) {
            if (!voiceCandidateRef.current) voiceCandidateRef.current = now;
            if (now - voiceCandidateRef.current < 220) {
              vadFrame.current = requestAnimationFrame(monitor);
              return;
            }
            if (resumeTimer.current) clearTimeout(resumeTimer.current);
            speakingRef.current = true; speechStartedRef.current = now;
            voiceChunks.current = [...preVoiceChunks.current];
            preVoiceChunks.current = [];
            if (audio.current && !audio.current.paused) resumeRef.current = true;
            audio.current?.pause(); setVoicePhase("listening"); setContentMode("discussion");
          }
          lastVoiceRef.current = now;
        } else if (speakingRef.current) {
          if (volume > silenceThreshold) lastVoiceRef.current = now;
          const silentFor = now - lastVoiceRef.current;
          const speakingFor = now - speechStartedRef.current;
          if (silentFor > 700 && speakingFor > 300) {
            finishSpeech();
          }
        } else {
          voiceCandidateRef.current = 0;
        }
        vadFrame.current = requestAnimationFrame(monitor);
      };
      monitor();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "无法启动麦克风");
      stopVoice();
    }
  }
  function stopVoice() {
    voiceActiveRef.current = false; voiceBusyRef.current = false; speakingRef.current = false;
    if (resumeTimer.current) clearTimeout(resumeTimer.current);
    if (vadFrame.current) cancelAnimationFrame(vadFrame.current);
    vadFrame.current = null;
    micProcessor.current?.disconnect(); micSource.current?.disconnect(); micStream.current?.getTracks().forEach((track) => track.stop());
    micContext.current?.close().catch(() => {});
    micProcessor.current = null; micSource.current = null; micStream.current = null; micContext.current = null;
    setVoiceActive(false); setVoicePhase("idle"); setContentMode("subtitles");
    if (resumeRef.current) audio.current?.play().catch(() => {});
    resumeRef.current = false;
  }
  function cycleSpeed(kind: "podcast" | "discussion") {
    const rates = [.75, 1, 1.25, 1.5, 1.75, 2];
    if (kind === "podcast") {
      const next = rates[(rates.indexOf(podcastSpeed) + 1) % rates.length];
      setPodcastSpeed(next); if (audio.current) audio.current.playbackRate = next;
    } else setDiscussionSpeed(rates[(rates.indexOf(discussionSpeed) + 1) % rates.length]);
  }

  if (selected) return (
    <main className="player-shell">
      <header className="player-head">
        <button className="quiet-button" onClick={closeEpisode}>返回</button>
        <div><small>{selected.podcast_title}</small><strong>{selected.title}</strong></div>
        <div className="header-actions">
          <button className="theme-button" onClick={() => void toggleFullscreen()} aria-label={isFullscreen ? "退出全屏" : "进入全屏"}>{isFullscreen ? "⊙" : "⛶"}</button>
          <button className="theme-button" onClick={toggleTheme}>{theme === "dark" ? "☀" : "☾"}</button>
        </div>
      </header>
      <section className="caption-stage" aria-live="polite">
        {contentMode === "discussion" ? (
          <div ref={discussionView} className="discussion-feed">
            {turns.length ? turns.map((turn, index) => (
              <article key={`${index}-${turn.question}`} className={index === turns.length - 1 ? "active" : ""}>
                <small>你</small><p>{turn.question}</p><small>AI</small><p>{turn.answer}</p>
              </article>
            )) : <p className="placeholder">请开始说话或输入问题。</p>}
          </div>
        ) : visibleCues.length ? visibleCues.map((cue) => {
          const active = cue.originalIndex === activeCue;
          const words = cue.text.split(/(\s+)/);
          const cueEnd = cue.end ?? transcript[cue.originalIndex + 1]?.start ?? cue.start + 8;
          const spoken = active ? Math.floor(words.length * Math.max(0, Math.min(1, (time - cue.start) / Math.max(.2, cueEnd - cue.start)))) : -1;
          return (
            <button key={`${cue.start}-${cue.text}`} className={`cue ${active ? "active" : ""}`}
              onClick={() => { if (audio.current) audio.current.currentTime = cue.start; }}>
              <small>{Math.floor(cue.start / 60)}:{String(Math.floor(cue.start % 60)).padStart(2, "0")}{cue.speaker ? ` · ${cue.speaker}` : ""}</small>
              <span>{words.map((word, index) => <span key={`${index}-${word}`} className={active && index <= spoken ? "spoken" : ""}>{word}</span>)}</span>
            </button>
          );
        }) : <p className="placeholder">这期节目没有可用字幕。</p>}
      </section>
      <section className="chapter-strip">
        <button disabled={activeChapter <= 0} onClick={() => { if (audio.current) audio.current.currentTime = chapters[Math.max(0, activeChapter - 1)].start_seconds; }}>上一章</button>
        <div><small>CHAPTER {chapters.length ? activeChapter + 1 : 0} / {chapters.length}</small><strong>{chapters[activeChapter]?.title ?? "暂无章节"}</strong><span>{chapters[activeChapter]?.summary}</span></div>
        <button disabled={activeChapter >= chapters.length - 1} onClick={() => { if (audio.current) audio.current.currentTime = chapters[Math.min(chapters.length - 1, activeChapter + 1)].start_seconds; }}>下一章</button>
      </section>
      <audio ref={audio} src={selected.audio_url} controls onTimeUpdate={(event) => setTime(event.currentTarget.currentTime)} />
      <nav className="control-bar">
        <div className="control-side control-left">
          <button onClick={() => { if (audio.current) audio.current.currentTime = chapters[Math.max(0, activeChapter - 1)]?.start_seconds ?? 0; }}>上一章</button>
          <button onClick={() => { if (audio.current) audio.current.currentTime = chapters[Math.min(chapters.length - 1, activeChapter + 1)]?.start_seconds ?? time; }}>下一章</button>
        </div>
        <button onClick={() => void (voiceActive ? stopVoice() : startVoice())} className={`voice-orb ${voicePhase}`} aria-label={voiceActive ? "结束讨论" : "开始讨论"}><span>●</span><small>{voicePhaseLabels[voicePhase]}</small></button>
        <div className="control-side control-right">
          <button onClick={() => cycleSpeed("podcast")}>节目 {podcastSpeed}×</button>
          <button onClick={() => cycleSpeed("discussion")}>讨论 {discussionSpeed}×</button>
          <button onClick={() => setContentMode(contentMode === "subtitles" ? "discussion" : "subtitles")}>{contentMode === "subtitles" ? "字幕" : "讨论"}</button>
        </div>
      </nav>
      <select className="voice-select" value={voice} onChange={(event) => setVoice(event.target.value)}>
        <option value="wenrounansheng">温柔男声</option><option value="qingchunshaonv">青春少女</option>
        <option value="elegantgentle-female">优雅女声</option><option value="livelybreezy-female">轻快女声</option>
      </select>
    </main>
  );

  return (
    <main className="home-shell">
      <div className="home-actions">
        <button className="theme-button" onClick={() => void toggleFullscreen()}>{isFullscreen ? "⊙ 退出全屏" : "⛶ 全屏"}</button>
        <button className="theme-button" onClick={toggleTheme}>{theme === "dark" ? "☀ 浅色" : "☾ 深色"}</button>
      </div>
      <header className="home-head"><div><p className="eyebrow">YOUR MORNING LISTEN</p><h1>今天，听点<br /><em>真正值得的。</em></h1><p>内容由 Spark 每日预处理，语音输入由 StepFun 处理，讨论推理默认使用 DeepSeek。</p></div><aside><strong>云端播放服务</strong><small>DeepSeek · StepFun Realtime</small></aside></header>
      {error && <section className="access-panel"><span>{error}</span><input type="password" value={token} onChange={(event) => setToken(event.target.value)} placeholder="访问令牌" /><button onClick={() => { localStorage.setItem("commute-cast-access-token", token); load(token).catch((cause) => setError(cause.message)); }}>连接</button></section>}
      <section className="episode-list">{episodes.map((episode) => <article key={episode.id}><div><small>{episode.podcast_title} · {minutes(episode.duration_seconds)} · {Math.round(episode.score * 100)}% MATCH</small><h2>{episode.title}</h2><p>{episode.reason}</p><div className="tags">{episode.highlights?.map((item) => <span key={item}>{item}</span>)}</div></div><button onClick={() => openEpisode(episode).catch((cause) => setError(cause.message))}>播放这一期</button></article>)}</section>
    </main>
  );
}
