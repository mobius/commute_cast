import { get } from "@vercel/blob";
import WebSocket from "ws";
import { z } from "zod";
import { isAuthorized } from "@/lib/auth";
import { getEpisode } from "@/lib/db";
import type { TranscriptCue } from "@/lib/types";

export const runtime = "nodejs";
export const maxDuration = 300;

const schema = z.object({
  episodeId: z.coerce.number().int().positive(),
  positionSeconds: z.number().nonnegative().default(0),
  audio: z.string().min(100).max(20_000_000),
  voice: z.string().max(80).default("wenrounansheng"),
});

async function nearbyTranscript(url: string, position: number) {
  const result = await get(url, { access: "private" });
  if (!result?.stream) return "";
  const cues = await new Response(result.stream).json() as TranscriptCue[];
  return cues
    .filter((cue) => Math.abs(cue.start - position) <= 90)
    .map((cue) => `${cue.speaker ? `${cue.speaker}: ` : ""}${cue.text}`)
    .join("\n")
    .slice(0, 10000);
}

function stepfunTurn(input: {
  audio: string;
  instructions: string;
  voice: string;
}, onEvent: (event: Record<string, unknown>) => void) {
  const apiKey = process.env.STEPFUN_API_KEY;
  if (!apiKey) throw new Error("STEPFUN_API_KEY is not configured");
  const model = process.env.STEPFUN_REALTIME_MODEL || "stepaudio-2.5-realtime";
  const realtimeUrl = process.env.STEPFUN_REALTIME_URL
    || "wss://api.stepfun.com/step_plan/v1/realtime";

  return new Promise<{ audio: string; transcript: string; question: string }>((resolve, reject) => {
    const socket = new WebSocket(
      `${realtimeUrl}?model=${encodeURIComponent(model)}`,
      { headers: { Authorization: `Bearer ${apiKey}` } },
    );
    let transcript = "";
    let question = "";
    let started = false;
    let responseDone = false;
    let finishTimer: ReturnType<typeof setTimeout> | undefined;
    let settled = false;
    const timeout = setTimeout(() => {
      socket.terminate();
      reject(new Error("StepFun Realtime timed out"));
    }, 90000);
    const finish = (error?: Error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      if (finishTimer) clearTimeout(finishTimer);
      socket.close();
      if (error) reject(error);
      else resolve({
        audio: "",
        transcript: transcript.trim(),
        question: question.trim(),
      });
    };
    socket.on("error", (error) => finish(error));
    socket.on("message", (raw) => {
      const event = JSON.parse(raw.toString()) as Record<string, unknown>;
      const type = String(event.type || "");
      if (type === "session.created") {
        socket.send(JSON.stringify({
          type: "session.update",
          session: {
            instructions: input.instructions,
            modalities: ["text", "audio"],
            input_audio_format: "pcm16",
            output_audio_format: "pcm16",
            voice: input.voice,
            turn_detection: null,
          },
        }));
      } else if (type === "session.updated" && !started) {
        started = true;
        socket.send(JSON.stringify({ type: "input_audio_buffer.append", audio: input.audio }));
        socket.send(JSON.stringify({ type: "input_audio_buffer.commit" }));
        socket.send(JSON.stringify({ type: "response.create" }));
      } else if (type === "response.audio.delta" && typeof event.delta === "string") {
        onEvent({ type: "audio", audio: event.delta });
      } else if (
        (type === "response.audio_transcript.delta" || type === "response.text.delta")
        && typeof event.delta === "string"
      ) {
        transcript += event.delta;
        onEvent({ type: "answer_delta", delta: event.delta });
      } else if (
        type === "conversation.item.input_audio_transcription.completed"
        && typeof event.transcript === "string"
      ) {
        question = event.transcript;
        onEvent({ type: "question", question });
        if (responseDone) finish();
      } else if (type === "conversation.item.created") {
        const item = event.item as {
          role?: string;
          content?: Array<{ transcript?: string; text?: string }>;
        } | undefined;
        if (item?.role === "user") {
          question = item.content?.map((part) => part.transcript || part.text || "").join("") || question;
          if (question) onEvent({ type: "question", question });
        }
      } else if (type === "response.done") {
        responseDone = true;
        if (question) finish();
        else finishTimer = setTimeout(() => finish(), 600);
      } else if (type === "error") {
        const detail = event.error as { message?: string } | undefined;
        finish(new Error(detail?.message || "StepFun Realtime error"));
      }
    });
  });
}

export async function POST(request: Request) {
  if (!isAuthorized(request, "COMMUTECAST_ACCESS_TOKEN")) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }
  try {
    const input = schema.parse(await request.json());
    const episode = await getEpisode(input.episodeId);
    if (!episode) return Response.json({ error: "Episode not found" }, { status: 404 });
    const context = await nearbyTranscript(
      String(episode.transcript_blob_url),
      input.positionSeconds,
    );
    const encoder = new TextEncoder();
    const stream = new ReadableStream({
      start(controller) {
        const emit = (event: Record<string, unknown>) => {
          controller.enqueue(encoder.encode(`${JSON.stringify(event)}\n`));
        };
        void stepfunTurn({
          audio: input.audio,
          voice: input.voice,
          instructions: [
            "你是用户的播客共同收听者。用自然、简洁的中文语音回答，通常不超过10秒。",
            "先回应问题，再指出节目依据或值得继续思考之处。不要输出思考过程。",
            `节目：${episode.podcast_title} — ${episode.title}`,
            `当前位置附近字幕：\n${context || "暂无字幕"}`,
          ].join("\n\n"),
        }, emit).then((result) => {
          emit({ type: "done", question: result.question, answer: result.transcript });
          controller.close();
        }).catch((error) => {
          const message = error instanceof Error ? error.message : "Voice discussion failed";
          console.error("StepFun streaming discussion failed", {
            message,
            region: process.env.VERCEL_REGION || "local",
          });
          emit({
            type: "error",
            error: /\b402\b/.test(message)
              ? "StepFun API 返回 402：请检查账户余额、Realtime 模型权限与 API Key 的计费状态。"
              : message,
          });
          controller.close();
        });
      },
    });
    return new Response(stream, {
      headers: {
        "Content-Type": "application/x-ndjson; charset=utf-8",
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
      },
    });
  } catch (error) {
    console.error("StepFun voice discussion failed", error);
    const message = error instanceof Error ? error.message : "Voice discussion failed";
    const paymentRequired = /\b402\b/.test(message);
    return Response.json(
      {
        error: paymentRequired
          ? "StepFun API 返回 402：请检查账户余额、Realtime 模型权限与 API Key 的计费状态。"
          : message,
      },
      { status: paymentRequired ? 402 : 400 },
    );
  }
}
