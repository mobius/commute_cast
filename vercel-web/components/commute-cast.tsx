"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { Chapter, TranscriptCue } from "@/lib/types";

type Episode = {
  id: number;
  rank: number;
  score: number;
  reason: string;
  highlights: string[];
  podcast_title: string;
  title: string;
  description: string;
  audio_url: string;
  image_url: string;
  duration_seconds?: number;
  recommendation_date: string;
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

export function CommuteCast() {
  const audio = useRef<HTMLAudioElement>(null);
  const [token, setToken] = useState("");
  const [episodes, setEpisodes] = useState<Episode[]>([]);
  const [providers, setProviders] = useState<string[]>([]);
  const [provider, setProvider] = useState("minimax");
  const [selected, setSelected] = useState<Episode | null>(null);
  const [transcript, setTranscript] = useState<TranscriptCue[]>([]);
  const [chapters, setChapters] = useState<Chapter[]>([]);
  const [time, setTime] = useState(0);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState("");

  async function load(accessToken = token) {
    setError("");
    const response = await fetch("/api/recommendations", {
      headers: authHeaders(accessToken),
    });
    if (!response.ok) throw new Error(response.status === 401 ? "需要访问令牌" : "无法读取推荐");
    const data = await response.json();
    setEpisodes(data.episodes);
    setProviders(data.providers);
    if (data.providers.length && !data.providers.includes(provider)) setProvider(data.providers[0]);
  }

  useEffect(() => {
    const saved = localStorage.getItem("commute-cast-access-token") ?? "";
    setToken(saved);
    load(saved).catch((cause) => setError(cause.message));
    // Initial load only; token is explicitly applied by the user.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function openEpisode(episode: Episode) {
    setSelected(episode);
    setAnswer("");
    const response = await fetch(`/api/episodes/${episode.id}/content`, {
      headers: authHeaders(token),
    });
    if (!response.ok) throw new Error("无法读取字幕与章节");
    const data = await response.json();
    setTranscript(data.transcript);
    setChapters(data.chapters);
    window.location.hash = `episode-${episode.id}`;
    requestAnimationFrame(() => audio.current?.play().catch(() => {}));
  }

  const activeCue = useMemo(() => {
    let index = -1;
    transcript.forEach((cue, cueIndex) => {
      if (cue.start <= time) index = cueIndex;
    });
    return index;
  }, [time, transcript]);

  const visibleCues = useMemo(() => {
    const start = activeCue < 0
      ? 0
      : Math.max(0, Math.min(transcript.length - 6, activeCue - 2));
    return transcript.slice(start, start + 6).map((cue, offset) => ({
      ...cue,
      originalIndex: start + offset,
    }));
  }, [activeCue, transcript]);

  const activeChapter = useMemo(() => {
    let index = 0;
    chapters.forEach((chapter, chapterIndex) => {
      if (chapter.start_seconds <= time) index = chapterIndex;
    });
    return index;
  }, [chapters, time]);

  async function discuss() {
    if (!selected || !question.trim() || asking) return;
    setAsking(true);
    setAnswer("");
    audio.current?.pause();
    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: authHeaders(token, true),
        body: JSON.stringify({
          episodeId: selected.id,
          positionSeconds: time,
          provider,
          question,
        }),
      });
      if (!response.ok || !response.body) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.error || "讨论请求失败");
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        setAnswer((current) => current + decoder.decode(value, { stream: true }));
      }
      setQuestion("");
    } catch (cause) {
      setAnswer(cause instanceof Error ? cause.message : "讨论失败");
    } finally {
      setAsking(false);
    }
  }

  if (selected) {
    return (
      <main className="player-shell">
        <header className="player-head">
          <button className="quiet-button" onClick={() => {
            audio.current?.pause();
            setSelected(null);
            history.replaceState(null, "", location.pathname);
          }}>返回列表</button>
          <div>
            <small>{selected.podcast_title}</small>
            <strong>{selected.title}</strong>
          </div>
        </header>

        <section className="caption-stage" aria-live="polite">
          {answer ? (
            <div className="discussion-answer">
              <small>{provider} · 讨论回答</small>
              <p>{answer}</p>
            </div>
          ) : visibleCues.map((cue) => (
            <button
              key={`${cue.start}-${cue.text}`}
              className={`cue ${cue.originalIndex === activeCue ? "active" : ""}`}
              onClick={() => { if (audio.current) audio.current.currentTime = cue.start; }}
            >
              <small>{Math.floor(cue.start / 60)}:{String(Math.floor(cue.start % 60)).padStart(2, "0")}{cue.speaker ? ` · ${cue.speaker}` : ""}</small>
              <span>{cue.text}</span>
            </button>
          ))}
        </section>

        <section className="chapter-strip">
          <button disabled={activeChapter <= 0} onClick={() => {
            if (audio.current) audio.current.currentTime = chapters[Math.max(0, activeChapter - 1)].start_seconds;
          }}>上一章</button>
          <div>
            <small>CHAPTER {chapters.length ? activeChapter + 1 : 0} / {chapters.length}</small>
            <strong>{chapters[activeChapter]?.title ?? "暂无章节"}</strong>
            <span>{chapters[activeChapter]?.summary}</span>
          </div>
          <button disabled={activeChapter >= chapters.length - 1} onClick={() => {
            if (audio.current) audio.current.currentTime = chapters[Math.min(chapters.length - 1, activeChapter + 1)].start_seconds;
          }}>下一章</button>
        </section>

        <section className="discussion-composer">
          <select value={provider} onChange={(event) => setProvider(event.target.value)}>
            {providers.map((name) => <option key={name} value={name}>{name}</option>)}
          </select>
          <input
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Enter") discuss(); }}
            placeholder="针对当前内容提问…"
          />
          <button className="discuss-button" onClick={discuss} disabled={asking}>
            {asking ? "思考中" : "讨论"}
          </button>
        </section>
        <audio
          ref={audio}
          src={selected.audio_url}
          controls
          onTimeUpdate={(event) => setTime(event.currentTarget.currentTime)}
        />
      </main>
    );
  }

  return (
    <main className="home-shell">
      <header className="home-head">
        <div>
          <p className="eyebrow">YOUR MORNING LISTEN</p>
          <h1>今天，听点<br /><em>真正值得的。</em></h1>
          <p>内容由 Spark 每日预处理，播放讨论由你选择的云端 AI 完成。</p>
        </div>
        <aside>
          <strong>{providers.length ? `${providers.length} 个播放 AI 可用` : "正在连接服务"}</strong>
          <small>{providers.join(" · ") || "等待发布数据"}</small>
        </aside>
      </header>

      {error && (
        <section className="access-panel">
          <span>{error}</span>
          <input
            type="password"
            value={token}
            onChange={(event) => setToken(event.target.value)}
            placeholder="访问令牌（如已启用）"
          />
          <button onClick={() => {
            localStorage.setItem("commute-cast-access-token", token);
            load(token).catch((cause) => setError(cause.message));
          }}>连接</button>
        </section>
      )}

      <section className="episode-list">
        {episodes.map((episode) => (
          <article key={episode.id}>
            <div>
              <small>{episode.podcast_title} · {minutes(episode.duration_seconds)} · {Math.round(episode.score * 100)}% MATCH</small>
              <h2>{episode.title}</h2>
              <p>{episode.reason}</p>
              <div className="tags">{episode.highlights?.map((item) => <span key={item}>{item}</span>)}</div>
            </div>
            <button onClick={() => openEpisode(episode).catch((cause) => setError(cause.message))}>播放这一期</button>
          </article>
        ))}
      </section>
    </main>
  );
}
